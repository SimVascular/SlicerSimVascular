/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "vtkMRMLMarkupsEllipseNode.h"

// Ellipse MRML includes
#include "vtkMRMLMeasurementEllipseAxis.h"

// MRML includes
#include <vtkMRMLTransformNode.h>

// VTK includes
#include <vtkCollection.h>
#include <vtkGeneralTransform.h>
#include <vtkMath.h>
#include <vtkNew.h>
#include <vtkObjectFactory.h>

//--------------------------------------------------------------------------------
vtkMRMLNodeNewMacro(vtkMRMLMarkupsEllipseNode);

//--------------------------------------------------------------------------------
vtkMRMLMarkupsEllipseNode::vtkMRMLMarkupsEllipseNode()
{
  this->TypeDisplayName = vtkMRMLTr("vtkMRMLMarkupsEllipseNode", "Ellipse");
  this->RequiredNumberOfControlPoints = 3;
  this->MaximumNumberOfControlPoints = 3;

  // Setup measurements calculated for this markup type
  vtkNew<vtkMRMLMeasurementEllipseAxis> axis1Measurement;
  axis1Measurement->SetName("radius-1");
  axis1Measurement->SetAxisControlPointIndex(1);
  axis1Measurement->SetInputMRMLNode(this);
  this->Measurements->AddItem(axis1Measurement);

  vtkNew<vtkMRMLMeasurementEllipseAxis> axis2Measurement;
  axis2Measurement->SetName("radius-2");
  axis2Measurement->SetAxisControlPointIndex(2);
  axis2Measurement->SetInputMRMLNode(this);
  this->Measurements->AddItem(axis2Measurement);
}

//--------------------------------------------------------------------------------
vtkMRMLMarkupsEllipseNode::~vtkMRMLMarkupsEllipseNode() = default;

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
  os << indent << "Normal: (" << this->Normal[0] << ", " << this->Normal[1] << ", " << this->Normal[2] << ")\n";
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::GetCenter(double center[3])
{
  if (!center)
  {
    vtkErrorMacro("GetCenter: Invalid center argument");
    return;
  }
  center[0] = center[1] = center[2] = 0.0;
  if (this->GetNumberOfControlPoints() < 1)
  {
    return;
  }
  this->GetNthControlPointPosition(0, center);
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::GetCenterWorld(double center[3])
{
  if (!center)
  {
    vtkErrorMacro("GetCenterWorld: Invalid center argument");
    return;
  }
  center[0] = center[1] = center[2] = 0.0;
  if (this->GetNumberOfControlPoints() < 1)
  {
    return;
  }
  this->GetNthControlPointPositionWorld(0, center);
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::GetAxis1VectorWorld(double v[3])
{
  v[0] = v[1] = v[2] = 0.0;
  if (!v || this->GetNumberOfControlPoints() < 2)
  {
    return;
  }
  double center[3] = { 0.0 };
  double p1[3] = { 0.0 };
  this->GetNthControlPointPositionWorld(0, center);
  this->GetNthControlPointPositionWorld(1, p1);
  vtkMath::Subtract(p1, center, v);
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::GetAxis2VectorWorld(double v[3])
{
  v[0] = v[1] = v[2] = 0.0;
  if (!v || this->GetNumberOfControlPoints() < 3)
  {
    return;
  }
  double center[3] = { 0.0 };
  double p2[3] = { 0.0 };
  this->GetNthControlPointPositionWorld(0, center);
  this->GetNthControlPointPositionWorld(2, p2);
  vtkMath::Subtract(p2, center, v);
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::GetNormal(double normal[3])
{
  if (!normal)
  {
    vtkErrorMacro("GetNormal: Invalid normal argument");
    return;
  }
  normal[0] = this->Normal[0];
  normal[1] = this->Normal[1];
  normal[2] = this->Normal[2];
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::SetNormal(const double normal[3])
{
  if (!normal)
  {
    vtkErrorMacro("SetNormal: Invalid normal argument");
    return;
  }

  double newNormal[3] = { normal[0], normal[1], normal[2] };
  if (vtkMath::Normalize(newNormal) < 1e-6)
  {
    vtkErrorMacro("SetNormal: Invalid normal (zero length)");
    return;
  }

  if (this->Normal[0] == newNormal[0] && this->Normal[1] == newNormal[1] && this->Normal[2] == newNormal[2])
  {
    return;
  }

  this->Normal[0] = newNormal[0];
  this->Normal[1] = newNormal[1];
  this->Normal[2] = newNormal[2];
  this->Modified();
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::SetNormal(double x, double y, double z)
{
  double normal[3] = { x, y, z };
  this->SetNormal(normal);
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::GetNormalWorld(double normalWorld[3])
{
  if (!normalWorld)
  {
    vtkErrorMacro("GetNormalWorld: Invalid normal argument");
    return;
  }

  normalWorld[0] = this->Normal[0];
  normalWorld[1] = this->Normal[1];
  normalWorld[2] = this->Normal[2];

  vtkMRMLTransformNode* transformNode = this->GetParentTransformNode();
  if (!transformNode)
  {
    return;
  }

  double center[3] = { 0.0 };
  this->GetCenter(center);

  vtkNew<vtkGeneralTransform> transformToWorld;
  transformNode->GetTransformToWorld(transformToWorld);
  transformToWorld->TransformVectorAtPoint(center, this->Normal, normalWorld);
  vtkMath::Normalize(normalWorld);
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsEllipseNode::SetNormalWorld(const double normalWorld[3])
{
  if (!normalWorld)
  {
    vtkErrorMacro("SetNormalWorld: Invalid normal argument");
    return;
  }

  double normal[3] = { normalWorld[0], normalWorld[1], normalWorld[2] };

  vtkMRMLTransformNode* transformNode = this->GetParentTransformNode();
  if (transformNode)
  {
    double centerWorld[3] = { 0.0 };
    this->GetCenterWorld(centerWorld);

    vtkNew<vtkGeneralTransform> transformFromWorld;
    transformNode->GetTransformFromWorld(transformFromWorld);
    transformFromWorld->TransformVectorAtPoint(centerWorld, normalWorld, normal);
  }

  this->SetNormal(normal);
}
