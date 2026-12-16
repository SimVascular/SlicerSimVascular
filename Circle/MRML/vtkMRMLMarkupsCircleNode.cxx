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

#include "vtkMRMLMarkupsCircleNode.h"

// Circle MRML includes
#include "vtkMRMLMeasurementCircleRadius.h"

// MRML includes
#include <vtkMRMLTransformNode.h>

// VTK includes
#include <vtkCollection.h>
#include <vtkGeneralTransform.h>
#include <vtkMath.h>
#include <vtkNew.h>
#include <vtkObjectFactory.h>

//--------------------------------------------------------------------------------
vtkMRMLNodeNewMacro(vtkMRMLMarkupsCircleNode);

//--------------------------------------------------------------------------------
vtkMRMLMarkupsCircleNode::vtkMRMLMarkupsCircleNode()
{
  this->TypeDisplayName = vtkMRMLTr("vtkMRMLMarkupsCircleNode", "Circle");
  this->RequiredNumberOfControlPoints = 2;
  this->MaximumNumberOfControlPoints = 2;

  // Setup measurements calculated for this markup type
  vtkNew<vtkMRMLMeasurementCircleRadius> radiusMeasurement;
  radiusMeasurement->SetName("radius");
  radiusMeasurement->SetInputMRMLNode(this);
  this->Measurements->AddItem(radiusMeasurement);
}

//--------------------------------------------------------------------------------
vtkMRMLMarkupsCircleNode::~vtkMRMLMarkupsCircleNode() = default;

//----------------------------------------------------------------------------
void vtkMRMLMarkupsCircleNode::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
  os << indent << "Normal: (" << this->Normal[0] << ", " << this->Normal[1] << ", " << this->Normal[2] << ")\n";
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsCircleNode::GetCenter(double center[3])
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
void vtkMRMLMarkupsCircleNode::GetCenterWorld(double center[3])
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
double vtkMRMLMarkupsCircleNode::GetRadius()
{
  if (this->GetNumberOfControlPoints() < 2)
  {
    return 0.0;
  }
  double center[3] = { 0.0 };
  double radiusPoint[3] = { 0.0 };
  this->GetNthControlPointPosition(0, center);
  this->GetNthControlPointPosition(1, radiusPoint);
  return sqrt(vtkMath::Distance2BetweenPoints(center, radiusPoint));
}

//----------------------------------------------------------------------------
double vtkMRMLMarkupsCircleNode::GetRadiusWorld()
{
  if (this->GetNumberOfControlPoints() < 2)
  {
    return 0.0;
  }
  double center[3] = { 0.0 };
  double radiusPoint[3] = { 0.0 };
  this->GetNthControlPointPositionWorld(0, center);
  this->GetNthControlPointPositionWorld(1, radiusPoint);
  return sqrt(vtkMath::Distance2BetweenPoints(center, radiusPoint));
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsCircleNode::GetNormal(double normal[3])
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
void vtkMRMLMarkupsCircleNode::SetNormal(const double normal[3])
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
void vtkMRMLMarkupsCircleNode::SetNormal(double x, double y, double z)
{
  double normal[3] = { x, y, z };
  this->SetNormal(normal);
}

//----------------------------------------------------------------------------
void vtkMRMLMarkupsCircleNode::GetNormalWorld(double normalWorld[3])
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
void vtkMRMLMarkupsCircleNode::SetNormalWorld(const double normalWorld[3])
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
