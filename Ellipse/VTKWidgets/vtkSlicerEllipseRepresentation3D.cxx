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

#include "vtkSlicerEllipseRepresentation3D.h"

#include "vtkMRMLMarkupsEllipseNode.h"

// VTK includes
#include <vtkActor.h>
#include <vtkCellArray.h>
#include <vtkLineSource.h>
#include <vtkMath.h>
#include <vtkNew.h>
#include <vtkPoints.h>
#include <vtkPolyData.h>
#include <vtkPolyDataMapper.h>

//------------------------------------------------------------------------------
vtkStandardNewMacro(vtkSlicerEllipseRepresentation3D);

//------------------------------------------------------------------------------
vtkSlicerEllipseRepresentation3D::vtkSlicerEllipseRepresentation3D()
{
  this->EllipseWorldPoints = vtkSmartPointer<vtkPoints>::New();
  this->EllipseWorldPoints->SetNumberOfPoints(vtkSlicerEllipseRepresentation3D::EllipseResolution);

  vtkNew<vtkCellArray> lines;
  lines->InsertNextCell(vtkSlicerEllipseRepresentation3D::EllipseResolution + 1);
  for (int i = 0; i < vtkSlicerEllipseRepresentation3D::EllipseResolution; ++i)
  {
    lines->InsertCellPoint(i);
  }
  lines->InsertCellPoint(0); // close the loop

  this->EllipsePolyData = vtkSmartPointer<vtkPolyData>::New();
  this->EllipsePolyData->SetPoints(this->EllipseWorldPoints);
  this->EllipsePolyData->SetLines(lines);

  this->EllipseMapper = vtkSmartPointer<vtkPolyDataMapper>::New();
  this->EllipseMapper->SetInputData(this->EllipsePolyData);

  this->EllipseActor = vtkSmartPointer<vtkActor>::New();
  this->EllipseActor->SetMapper(this->EllipseMapper);

  this->Axis1Source = vtkSmartPointer<vtkLineSource>::New();
  this->Axis1Mapper = vtkSmartPointer<vtkPolyDataMapper>::New();
  this->Axis1Mapper->SetInputConnection(this->Axis1Source->GetOutputPort());
  this->Axis1Actor = vtkSmartPointer<vtkActor>::New();
  this->Axis1Actor->SetMapper(this->Axis1Mapper);

  this->Axis2Source = vtkSmartPointer<vtkLineSource>::New();
  this->Axis2Mapper = vtkSmartPointer<vtkPolyDataMapper>::New();
  this->Axis2Mapper->SetInputConnection(this->Axis2Source->GetOutputPort());
  this->Axis2Actor = vtkSmartPointer<vtkActor>::New();
  this->Axis2Actor->SetMapper(this->Axis2Mapper);
}

//------------------------------------------------------------------------------
vtkSlicerEllipseRepresentation3D::~vtkSlicerEllipseRepresentation3D() = default;

//------------------------------------------------------------------------------
void vtkSlicerEllipseRepresentation3D::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
}

//------------------------------------------------------------------------------
void vtkSlicerEllipseRepresentation3D::GetActors(vtkPropCollection* pc)
{
  this->Superclass::GetActors(pc);
  this->EllipseActor->GetActors(pc);
  this->Axis1Actor->GetActors(pc);
  this->Axis2Actor->GetActors(pc);
}

//------------------------------------------------------------------------------
void vtkSlicerEllipseRepresentation3D::ReleaseGraphicsResources(vtkWindow* win)
{
  this->Superclass::ReleaseGraphicsResources(win);
  this->EllipseActor->ReleaseGraphicsResources(win);
  this->Axis1Actor->ReleaseGraphicsResources(win);
  this->Axis2Actor->ReleaseGraphicsResources(win);
}

//------------------------------------------------------------------------------
int vtkSlicerEllipseRepresentation3D::RenderOverlay(vtkViewport* viewport)
{
  int count = this->Superclass::RenderOverlay(viewport);
  if (this->EllipseActor->GetVisibility())
  {
    count += this->EllipseActor->RenderOverlay(viewport);
  }
  if (this->Axis1Actor->GetVisibility())
  {
    count += this->Axis1Actor->RenderOverlay(viewport);
  }
  if (this->Axis2Actor->GetVisibility())
  {
    count += this->Axis2Actor->RenderOverlay(viewport);
  }
  return count;
}

//------------------------------------------------------------------------------
int vtkSlicerEllipseRepresentation3D::RenderOpaqueGeometry(vtkViewport* viewport)
{
  int count = this->Superclass::RenderOpaqueGeometry(viewport);
  if (this->EllipseActor->GetVisibility())
  {
    count += this->EllipseActor->RenderOpaqueGeometry(viewport);
  }
  if (this->Axis1Actor->GetVisibility())
  {
    count += this->Axis1Actor->RenderOpaqueGeometry(viewport);
  }
  if (this->Axis2Actor->GetVisibility())
  {
    count += this->Axis2Actor->RenderOpaqueGeometry(viewport);
  }
  return count;
}

//------------------------------------------------------------------------------
int vtkSlicerEllipseRepresentation3D::RenderTranslucentPolygonalGeometry(vtkViewport* viewport)
{
  int count = this->Superclass::RenderTranslucentPolygonalGeometry(viewport);
  if (this->EllipseActor->GetVisibility())
  {
    this->EllipseActor->SetPropertyKeys(this->GetPropertyKeys());
    count += this->EllipseActor->RenderTranslucentPolygonalGeometry(viewport);
  }
  if (this->Axis1Actor->GetVisibility())
  {
    this->Axis1Actor->SetPropertyKeys(this->GetPropertyKeys());
    count += this->Axis1Actor->RenderTranslucentPolygonalGeometry(viewport);
  }
  if (this->Axis2Actor->GetVisibility())
  {
    this->Axis2Actor->SetPropertyKeys(this->GetPropertyKeys());
    count += this->Axis2Actor->RenderTranslucentPolygonalGeometry(viewport);
  }
  return count;
}

//------------------------------------------------------------------------------
vtkTypeBool vtkSlicerEllipseRepresentation3D::HasTranslucentPolygonalGeometry()
{
  if (this->Superclass::HasTranslucentPolygonalGeometry())
  {
    return true;
  }

  if (this->EllipseActor->GetVisibility() && //
      this->EllipseActor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }

  if (this->Axis1Actor->GetVisibility() && //
      this->Axis1Actor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }

  if (this->Axis2Actor->GetVisibility() && //
      this->Axis2Actor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }

  return false;
}

//----------------------------------------------------------------------
void vtkSlicerEllipseRepresentation3D::UpdateFromMRML(vtkMRMLNode* caller, unsigned long event, void* callData /*=nullptr*/)
{
  this->Superclass::UpdateFromMRML(caller, event, callData);

  this->NeedToRenderOn();

  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(this->GetMarkupsNode());
  if (!ellipseNode || //
      ellipseNode->GetNumberOfDefinedControlPoints(true) != ellipseNode->GetRequiredNumberOfControlPoints() || //
      !this->IsDisplayable())
  {
    this->EllipseActor->SetVisibility(false);
    this->Axis1Actor->SetVisibility(false);
    this->Axis2Actor->SetVisibility(false);
    return;
  }

  this->BuildEllipseGeometry();
  this->EllipseActor->SetVisibility(true);
  this->Axis1Actor->SetVisibility(true);
  this->Axis2Actor->SetVisibility(true);
}

//------------------------------------------------------------------------------
void vtkSlicerEllipseRepresentation3D::BuildEllipseGeometry()
{
  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(this->GetMarkupsNode());
  if (!ellipseNode)
  {
    return;
  }

  double center[3] = { 0.0 };
  ellipseNode->GetCenterWorld(center);

  double v1[3] = { 0.0 };
  double v2[3] = { 0.0 };
  ellipseNode->GetAxis1VectorWorld(v1);
  ellipseNode->GetAxis2VectorWorld(v2);

  for (int i = 0; i < vtkSlicerEllipseRepresentation3D::EllipseResolution; ++i)
  {
    double theta = 2.0 * vtkMath::Pi() * i / vtkSlicerEllipseRepresentation3D::EllipseResolution;
    double cosTheta = cos(theta);
    double sinTheta = sin(theta);
    double point[3];
    for (int c = 0; c < 3; ++c)
    {
      point[c] = center[c] + v1[c] * cosTheta + v2[c] * sinTheta;
    }
    this->EllipseWorldPoints->SetPoint(i, point);
  }
  this->EllipseWorldPoints->Modified(); // This is needed to ensure that the EllipseMapper updates
  this->EllipsePolyData->Modified();

  double p1[3] = { center[0] + v1[0], center[1] + v1[1], center[2] + v1[2] };
  double p2[3] = { center[0] + v2[0], center[1] + v2[1], center[2] + v2[2] };
  this->Axis1Source->SetPoint1(center);
  this->Axis1Source->SetPoint2(p1);
  this->Axis2Source->SetPoint1(center);
  this->Axis2Source->SetPoint2(p2);
}
